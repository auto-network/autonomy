"""A removal that didn't happen is said at the computer it was for."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
PAGE = Path(__file__).resolve().parents[1]

_JS = r"""
global.window = {}; console.error = () => {};
// The ceremony modules aren't here: the first import fails, as any step may.
const page = new Function(require('fs').readFileSync(process.argv[1], 'utf8') + ';return fleetPage;')()();
(async () => {
  await page.beginRemove({ entryId: 'e1', displayLabel: 'Old laptop' });
  console.log(JSON.stringify([page.actionErrors.e1, page.actionBusy]));
})();
"""


def test_a_removal_that_failed_is_said_and_can_be_tried_again():
    said, busy = json.loads(subprocess.run(
        ["node", "-e", _JS, str(PAGE / "page.js")], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert said == "Old laptop was not removed. Try again." and busy is None
    assert 'x-text="actionErrors[machine.entryId]"' in (PAGE / "page.html").read_text()
